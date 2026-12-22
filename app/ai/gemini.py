"""
Google Gemini AI Provider.
Supports Gemini 2.5/3.x models via REST API with httpx.
Decoupled from heavy proprietary SDKs and local weight files.
"""

from typing import List, Dict, Any, Optional
import time
import re
import httpx
import numpy as np

from app.ai.base import AIProvider
from app.ai.mock import MockProvider
from app.ai.prompts import ANALYST_SYSTEM_PROMPT
from app.core.config import settings
from app.core.logging import get_logger

logger = get_logger("ai.gemini")


class GeminiProvider(AIProvider):
    """
    Direct Google Gemini REST API Provider.
    Calls https://generativelanguage.googleapis.com directly via httpx.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        model: Optional[str] = None,
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        temperature: float = 0.2,
        max_output_tokens: int = 2048,
        timeout: float = 30.0,
        client: Optional[httpx.Client] = None,
    ):
        self.api_key = api_key if api_key is not None else settings.GEMINI_API_KEY
        self.model = model or settings.GEMINI_MODEL or "gemini-2.5-flash"
        self.base_url = base_url.rstrip("/")
        self.temperature = temperature
        self.max_output_tokens = max_output_tokens
        self.timeout = timeout
        self.client = client
        self.provider_name = "Google Gemini"
        self.provider_key = "gemini"
        self.fallback = MockProvider()

    @property
    def runtime(self) -> str:
        return "Cloud/API"


    def list_models(self) -> Dict[str, Any]:
        """
        Fetch and parse available Gemini models via Google REST API.
        GET {base_url}/models?key={api_key}
        Filters for models supporting 'generateContent' for text generation/synthesis.
        Never logs or exposes plaintext API keys.
        """
        if not self.api_key:
            return {
                "success": False,
                "models": [],
                "total": 0,
                "error": "Google Gemini: API Key is not configured.",
                "latency_ms": 0.0,
            }

        url = f"{self.base_url}/models?key={self.api_key}"
        headers = {"Content-Type": "application/json"}

        t0 = time.perf_counter()
        cli = self.client or httpx.Client(timeout=min(self.timeout, 15.0))
        close_cli = self.client is None
        try:
            resp = cli.get(url, headers=headers)
            latency = round((time.perf_counter() - t0) * 1000, 1)

            if resp.status_code == 200:
                try:
                    data = resp.json()
                except Exception:
                    return {
                        "success": False,
                        "models": [],
                        "total": 0,
                        "error": "Google Gemini: Malformed JSON in models response.",
                        "latency_ms": latency,
                    }
                parsed = self.parse_model_catalog(data)
                return {
                    "success": True,
                    "models": parsed,
                    "total": len(parsed),
                    "error": None,
                    "latency_ms": latency,
                }
            elif resp.status_code in (400, 401, 403):
                return {
                    "success": False,
                    "models": [],
                    "total": 0,
                    "error": f"Google Gemini: Authentication or permission error (HTTP {resp.status_code}).",
                    "latency_ms": latency,
                }
            elif resp.status_code == 429:
                return {
                    "success": False,
                    "models": [],
                    "total": 0,
                    "error": "Google Gemini: Rate limit or quota exceeded (HTTP 429).",
                    "latency_ms": latency,
                }
            else:
                return {
                    "success": False,
                    "models": [],
                    "total": 0,
                    "error": f"Google Gemini: Endpoint returned HTTP {resp.status_code}.",
                    "latency_ms": latency,
                }
        except httpx.TimeoutException:
            latency = round((time.perf_counter() - t0) * 1000, 1)
            return {
                "success": False,
                "models": [],
                "total": 0,
                "error": f"Google Gemini: Request timed out after {min(self.timeout, 15.0)}s.",
                "latency_ms": latency,
            }
        except Exception as e:
            latency = round((time.perf_counter() - t0) * 1000, 1)
            err_msg = str(e)
            if self.api_key and self.api_key in err_msg:
                err_msg = err_msg.replace(self.api_key, "[REDACTED]")
            return {
                "success": False,
                "models": [],
                "total": 0,
                "error": f"Google Gemini: Connection error: {err_msg[:120]}",
                "latency_ms": latency,
            }
        finally:
            if close_cli:
                cli.close()

    @staticmethod
    def parse_model_catalog(raw_data: Any) -> List[Dict[str, Any]]:
        """
        Parse raw models JSON response from Google Gemini API.
        Filters for models supporting 'generateContent' (Requirement 8).
        Exposes: id, display_name, input_token_limit, output_token_limit,
                 supported_generation_methods, description, version.
        """
        if isinstance(raw_data, dict):
            raw_models = raw_data.get("models", [])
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
            name = item.get("name")
            if not name or not isinstance(name, str):
                continue

            # Strip 'models/' prefix for standard ID usage
            clean_id = name[7:] if name.startswith("models/") else name
            display_name = item.get("displayName") or clean_id
            methods = item.get("supportedGenerationMethods", [])

            # Requirement 8: Filter for models usable by text-generation/synthesis workflow
            if methods and "generateContent" not in methods:
                continue

            input_limit = item.get("inputTokenLimit")
            output_limit = item.get("outputTokenLimit")

            parsed.append({
                "id": clean_id,
                "raw_name": name,
                "name": clean_id,
                "display_name": display_name,
                "input_token_limit": input_limit,
                "output_token_limit": output_limit,
                "supported_generation_methods": methods,
                "description": item.get("description", ""),
                "version": item.get("version", ""),
                "temperature": item.get("temperature"),
            })

        return parsed

    def connection_test(self) -> Dict[str, Any]:
        """Test connectivity and authentication with Google Gemini endpoint."""
        if not self.api_key:
            return {
                "success": False,
                "latency_ms": 0.0,
                "message": "Google Gemini: API Key is not configured.",
                "model": self.model,
            }

        model_path = self.model[7:] if self.model.startswith("models/") else self.model
        url = f"{self.base_url}/models/{model_path}:generateContent?key={self.api_key}"
        payload = {
            "contents": [{"parts": [{"text": "ping"}]}],
            "generationConfig": {"maxOutputTokens": 2, "temperature": 0.0},
        }

        t0 = time.perf_counter()
        try:
            cli = self.client or httpx.Client(timeout=min(self.timeout, 10.0))
            close_cli = self.client is None
            try:
                resp = cli.post(url, json=payload)
            finally:
                if close_cli:
                    cli.close()
            latency = round((time.perf_counter() - t0) * 1000, 1)

            if resp.status_code == 200:
                return {
                    "success": True,
                    "latency_ms": latency,
                    "message": f"Google Gemini: Connection verified successfully using model '{self.model}' (HTTP 200).",
                    "model": self.model,
                }
            elif resp.status_code == 400 or resp.status_code == 403:
                return {
                    "success": False,
                    "latency_ms": latency,
                    "message": f"Google Gemini: Authentication or permission error (HTTP {resp.status_code}).",
                    "model": self.model,
                }
            elif resp.status_code == 429:
                return {
                    "success": False,
                    "latency_ms": latency,
                    "message": "Google Gemini: Quota or rate limit exceeded (HTTP 429).",
                    "model": self.model,
                }
            else:
                return {
                    "success": False,
                    "latency_ms": latency,
                    "message": f"Google Gemini: Endpoint returned HTTP {resp.status_code}.",
                    "model": self.model,
                }
        except httpx.TimeoutException:
            latency = round((time.perf_counter() - t0) * 1000, 1)
            return {
                "success": False,
                "latency_ms": latency,
                "message": f"Google Gemini: Request timed out after {min(self.timeout, 10.0)}s.",
                "model": self.model,
            }
        except Exception as e:
            latency = round((time.perf_counter() - t0) * 1000, 1)
            err_msg = str(e)
            if self.api_key and self.api_key in err_msg:
                err_msg = err_msg.replace(self.api_key, "[REDACTED]")
            return {
                "success": False,
                "latency_ms": latency,
                "message": f"Google Gemini: Connection error: {err_msg[:120]}",
                "model": self.model,
            }

    def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> str:
        """Call Gemini REST API directly or fallback to mock."""
        if not self.api_key:
            logger.info("No GEMINI_API_KEY configured; utilizing MockProvider.")
            return self.fallback.generate(prompt, system_prompt)

        sys_instruction = system_prompt or ANALYST_SYSTEM_PROMPT
        model_path = self.model[7:] if self.model.startswith("models/") else self.model
        url = f"{self.base_url}/models/{model_path}:generateContent?key={self.api_key}"

        payload = {
            "systemInstruction": {"parts": [{"text": sys_instruction}]},
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": temperature if temperature is not None else self.temperature,
                "maxOutputTokens": max_tokens if max_tokens is not None else self.max_output_tokens,
            },
        }

        cli = self.client or httpx.Client(timeout=self.timeout)
        close_cli = self.client is None
        try:
            resp = cli.post(url, json=payload)
        finally:
            if close_cli:
                cli.close()
        if resp.status_code == 200:
            try:
                data = resp.json()
            except Exception as e:
                raise ValueError(f"Google Gemini: Malformed JSON in response payload: {e}")

            candidates = data.get("candidates", [])
            if candidates and isinstance(candidates, list) and "content" in candidates[0]:
                parts = candidates[0]["content"].get("parts", [])
                if parts and isinstance(parts, list):
                    raw_text = parts[0].get("text", "").strip()
                    # Strip reasoning tags if present
                    cleaned = re.sub(r"<(?:think|thinking)>.*?</(?:think|thinking)>", "", raw_text, flags=re.DOTALL).strip()
                    if cleaned.startswith("Here's a thinking process:") and "\n\n" in cleaned:
                        p_parts = cleaned.split("\n\n", 1)
                        if any(sec in p_parts[1] for sec in ["OBSERVED", "COMPUTED", "INTERPRETED", "NOT ESTABLISHED"]):
                            cleaned = p_parts[1].strip()
                    return cleaned if cleaned else raw_text
            raise ValueError("Malformed response payload from Gemini API.")
        elif resp.status_code in (400, 401, 403):
            raise PermissionError(f"Google Gemini: HTTP {resp.status_code} Unauthorized / Invalid Key.")
        elif resp.status_code == 429:
            raise RuntimeError("Google Gemini: HTTP 429 Rate limit or quota exceeded.")
        else:
            raise RuntimeError(f"Google Gemini: HTTP {resp.status_code} - {resp.text[:200]}")

    def analyze(
        self,
        query_or_context: Any,
        context_or_prompt: Optional[Any] = None,
    ) -> str:
        """Analyze query and context with citations."""
        if isinstance(query_or_context, str) and isinstance(context_or_prompt, str):
            prompt = context_or_prompt
        elif isinstance(query_or_context, dict) and "formatted_prompt" in query_or_context:
            prompt = query_or_context["formatted_prompt"]
        elif isinstance(query_or_context, str) and isinstance(context_or_prompt, list):
            # Legacy format
            from app.ai.prompts import format_rag_prompt
            prompt = format_rag_prompt(query_or_context, context_or_prompt)
        else:
            prompt = str(query_or_context)

        return self.generate(prompt, ANALYST_SYSTEM_PROMPT)

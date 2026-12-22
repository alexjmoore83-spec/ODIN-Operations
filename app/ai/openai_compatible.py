"""
Generic OpenAI-Compatible AI Provider.
Supports OpenRouter, Ollama Cloud / remote endpoints, vLLM, Groq, and standard OpenAI-compatible APIs.
Uses httpx without proprietary SDKs or heavy local AI runtimes.
"""

from typing import List, Dict, Any, Optional
import time
import re
import httpx
import numpy as np

from app.ai.base import AIProvider
from app.ai.prompts import ANALYST_SYSTEM_PROMPT
from app.core.logging import get_logger

logger = get_logger("ai.openai_compatible")


class OpenAICompatibleProvider(AIProvider):
    """
    Standard OpenAI-compatible REST chat completions provider.
    Compatible with OpenRouter, Ollama Cloud, and generic OpenAI-compatible gateways.
    """

    def __init__(
        self,
        base_url: str = "https://openrouter.ai/api/v1",
        api_key: Optional[str] = None,
        model: str = "meta-llama/llama-3.1-8b-instruct",
        temperature: float = 0.2,
        max_tokens: int = 2048,
        timeout: float = 30.0,
        extra_headers: Optional[Dict[str, str]] = None,
        custom_headers: Optional[Dict[str, str]] = None,
        provider_name: str = "OpenAI-Compatible",
        provider_key: Optional[str] = None,
        client: Optional[httpx.Client] = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key or ""
        self.model = model
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.timeout = timeout
        self.provider_name = provider_name
        self.provider_key = provider_key or provider_name.lower().replace(" ", "_")
        self.extra_headers = extra_headers or custom_headers or {}
        self.custom_headers = self.extra_headers
        self.client = client

    @property
    def runtime(self) -> str:
        b = (self.base_url or "").lower()
        p = (self.provider_name or "").lower()
        if "openrouter" in p or "ollama cloud" in p:
            return "Cloud/API"
        if any(loc in b for loc in ["localhost", "127.0.0.1", "0.0.0.0", "::1", ".local"]):
            return "M4 / Metal"
        return "Cloud/API"

    def _get_headers(self) -> Dict[str, str]:
        headers = {
            "Content-Type": "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        # Safe custom headers (e.g. for OpenRouter app attribution)
        for k, v in self.extra_headers.items():
            if k.lower() not in ["authorization", "cookie"]:
                headers[k] = v

        return headers

    def _get_models_endpoint(self) -> str:
        """Resolve standard OpenAI-compatible models endpoint avoiding /v1/v1 duplication."""
        base = self.base_url.rstrip("/")
        if base.endswith("/v1"):
            return f"{base}/models"
        elif "/api" in base:
            return f"{base}/models" if base.endswith("/v1") else f"{base}/api/v1/models"
        else:
            return f"{base}/v1/models"

    def _get_chat_endpoint(self) -> str:
        """Resolve standard chat completions endpoint avoiding /v1/v1 duplication."""
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        if base.endswith("/v1") or "/api" in base:
            return f"{base}/chat/completions"
        return f"{base}/v1/chat/completions"

    def list_models(self) -> Dict[str, Any]:
        """
        Fetch and parse available models from the provider endpoint.
        Uses GET /models or /v1/models using the configured base_url.
        Never leaks or logs plaintext API keys.
        """
        if not self.api_key and "localhost" not in self.base_url and "127.0.0.1" not in self.base_url:
            return {
                "success": False,
                "models": [],
                "total": 0,
                "error": f"{self.provider_name}: API Key is not configured.",
                "latency_ms": 0.0,
            }

        base = self.base_url.rstrip("/")
        endpoint = self._get_models_endpoint()

        headers = self._get_headers()
        t0 = time.perf_counter()
        cli = self.client or httpx.Client(timeout=min(self.timeout, 15.0), follow_redirects=True)
        close_cli = self.client is None
        try:
            resp = cli.get(endpoint, headers=headers, follow_redirects=True)
            latency = round((time.perf_counter() - t0) * 1000, 1)

            # Fallback for servers with alternative model endpoint mounting
            if resp.status_code == 404:
                alt_endpoints = []
                if "ollama" in self.provider_name.lower():
                    alt_endpoints.append(f"{base}/api/tags" if not base.endswith("/v1") else f"{base[:-3]}/api/tags")
                if not base.endswith("/v1"):
                    alt_endpoints.append(f"{base}/models")
                elif base.endswith("/v1"):
                    alt_endpoints.append(f"{base[:-3]}/models")

                for alt in alt_endpoints:
                    try:
                        alt_resp = cli.get(alt, headers=headers, follow_redirects=True)
                        if alt_resp.status_code == 200:
                            resp = alt_resp
                            break
                    except Exception:
                        pass

            if resp.status_code == 200:
                try:
                    data = resp.json()
                except Exception:
                    return {
                        "success": False,
                        "models": [],
                        "total": 0,
                        "error": f"{self.provider_name}: Malformed JSON in models response.",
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
            elif resp.status_code == 401:
                return {
                    "success": False,
                    "models": [],
                    "total": 0,
                    "error": f"{self.provider_name}: Authentication failed (HTTP 401 Unauthorized).",
                    "latency_ms": latency,
                }
            elif resp.status_code == 404:
                return {
                    "success": False,
                    "models": [],
                    "total": 0,
                    "error": f"{self.provider_name}: Endpoint returned HTTP 404 (Model listing not supported on this endpoint).",
                    "latency_ms": latency,
                }
            elif resp.status_code == 429:
                return {
                    "success": False,
                    "models": [],
                    "total": 0,
                    "error": f"{self.provider_name}: Rate limit exceeded (HTTP 429).",
                    "latency_ms": latency,
                }
            else:
                return {
                    "success": False,
                    "models": [],
                    "total": 0,
                    "error": f"{self.provider_name}: Endpoint returned HTTP {resp.status_code}.",
                    "latency_ms": latency,
                }
        except httpx.TimeoutException:
            latency = round((time.perf_counter() - t0) * 1000, 1)
            return {
                "success": False,
                "models": [],
                "total": 0,
                "error": f"{self.provider_name}: Request timed out after {min(self.timeout, 15.0)}s.",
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
                "error": f"{self.provider_name}: Connection error: {err_msg[:120]}",
                "latency_ms": latency,
            }
        finally:
            if close_cli:
                cli.close()

    @staticmethod
    def parse_model_catalog(raw_data: Any) -> List[Dict[str, Any]]:
        """
        Parse raw models JSON response from provider.
        Supports standard OpenAI catalog (raw_data['data']) and Ollama native catalogs (raw_data['models']).
        Exposes: id, name, display_name, context_length, pricing, pricing_summary, is_free,
        description, details, owned_by, parameter_size, capabilities, cloud_status.
        Filters out non-text/embedding models.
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

            mid_lower = model_id.lower()
            details = item.get("details") or {}
            family = details.get("family", "").lower() if isinstance(details, dict) else ""
            families = [f.lower() for f in details.get("families", [])] if isinstance(details, dict) and isinstance(details.get("families"), list) else []

            raw_caps = item.get("capabilities") or []
            if isinstance(raw_caps, dict):
                caps_list = [k.lower() for k in raw_caps.keys()]
            elif isinstance(raw_caps, list):
                caps_list = [str(c).lower() for c in raw_caps]
            else:
                caps_list = []

            # Filter out non-text/embedding models (Requirement 9)
            is_embedding = (
                "embed" in mid_lower
                or "embedding" in mid_lower
                or "bge-" in mid_lower
                or "all-minilm" in mid_lower
                or "bert" in family
                or any("bert" in f for f in families)
                or (caps_list and "embedding" in caps_list and not any(c in caps_list for c in ("chat", "completion", "generate", "text")))
            )
            if is_embedding:
                continue

            name = item.get("name") or item.get("title") or item.get("display_name") or model_id
            display_name = item.get("display_name") or name
            context_length = item.get("context_length")
            if context_length is None:
                context_length = item.get("max_model_len")
            if context_length is None and isinstance(details, dict):
                context_length = details.get("context_length")

            pricing = item.get("pricing") or {}
            is_free = False
            pricing_summary = "Pricing N/A"
            if isinstance(pricing, dict) and pricing:
                try:
                    p_prompt = float(pricing.get("prompt", 0) or 0)
                    p_comp = float(pricing.get("completion", 0) or 0)
                    if p_prompt == 0.0 and p_comp == 0.0:
                        is_free = True
                        pricing_summary = "Free"
                    else:
                        prompt_per_m = p_prompt * 1_000_000
                        comp_per_m = p_comp * 1_000_000
                        pricing_summary = f"${prompt_per_m:.2f} in / ${comp_per_m:.2f} out per 1M"
                except (ValueError, TypeError):
                    pricing_summary = "Custom Pricing"
            elif item.get("owned_by") == "ollama" or details:
                pricing_summary = "Ollama Cloud / Local"

            owned_by = item.get("owned_by") or ""
            if not owned_by and isinstance(item.get("permission"), list) and item["permission"]:
                p0 = item["permission"][0]
                if isinstance(p0, dict):
                    owned_by = p0.get("organization") or ""

            param_size = details.get("parameter_size", "") if isinstance(details, dict) else ""
            cloud_status = item.get("status") or ("Available (Cloud)" if item.get("owned_by") == "ollama" else "Available")

            description = item.get("description", "")
            if not description and param_size:
                description = f"Parameters: {param_size}"
            elif not description and owned_by:
                description = f"Owner: {owned_by}"

            parsed.append({
                "id": model_id,
                "name": name,
                "display_name": display_name,
                "context_length": context_length,
                "pricing": pricing,
                "pricing_summary": pricing_summary,
                "is_free": is_free,
                "description": description,
                "details": details,
                "owned_by": owned_by,
                "parameter_size": param_size,
                "capabilities": caps_list or ["chat", "completion"],
                "cloud_status": cloud_status,
            })

        return parsed

    def connection_test(self) -> Dict[str, Any]:
        """Test connectivity and authentication with provider endpoint."""
        if not self.api_key and "localhost" not in self.base_url and "127.0.0.1" not in self.base_url:
            return {
                "success": False,
                "latency_ms": 0.0,
                "message": f"{self.provider_name}: API Key is not configured.",
                "model": self.model,
            }

        endpoint = self._get_chat_endpoint()
        headers = self._get_headers()
        payload = {
            "model": self.model,
            "messages": [
                {"role": "user", "content": "ping"}
            ],
            "max_tokens": 2,
            "temperature": 0.0,
        }

        t0 = time.perf_counter()
        try:
            cli = self.client or httpx.Client(timeout=min(self.timeout, 10.0), follow_redirects=True)
            close_cli = self.client is None
            try:
                resp = cli.post(endpoint, json=payload, headers=headers)
                if resp.status_code == 404 and endpoint.endswith("/v1/chat/completions"):
                    root_endpoint = endpoint[:-21] + "/chat/completions"
                    try:
                        root_resp = cli.post(root_endpoint, json=payload, headers=headers)
                        if root_resp.status_code in (200, 400, 401, 429):
                            resp = root_resp
                    except Exception:
                        pass
            finally:
                if close_cli:
                    cli.close()
            latency = round((time.perf_counter() - t0) * 1000, 1)

            if resp.status_code == 200:
                return {
                    "success": True,
                    "latency_ms": latency,
                    "message": f"{self.provider_name}: Connection verified successfully using model '{self.model}' (HTTP 200).",
                    "model": self.model,
                }
            elif resp.status_code == 401:
                return {
                    "success": False,
                    "latency_ms": latency,
                    "message": f"{self.provider_name}: Authentication failed (HTTP 401 Unauthorized).",
                    "model": self.model,
                }
            elif resp.status_code == 429:
                return {
                    "success": False,
                    "latency_ms": latency,
                    "message": f"{self.provider_name}: Rate limit or quota exceeded (HTTP 429).",
                    "model": self.model,
                }
            else:
                return {
                    "success": False,
                    "latency_ms": latency,
                    "message": f"{self.provider_name}: Endpoint returned HTTP {resp.status_code}.",
                    "model": self.model,
                }
        except httpx.TimeoutException:
            latency = round((time.perf_counter() - t0) * 1000, 1)
            return {
                "success": False,
                "latency_ms": latency,
                "message": f"{self.provider_name}: Request timed out after {min(self.timeout, 10.0)}s.",
                "model": self.model,
            }
        except Exception as e:
            latency = round((time.perf_counter() - t0) * 1000, 1)
            # Never include raw exceptions that might contain secrets
            err_msg = str(e)
            if self.api_key and self.api_key in err_msg:
                err_msg = err_msg.replace(self.api_key, "[REDACTED]")
            return {
                "success": False,
                "latency_ms": latency,
                "message": f"{self.provider_name}: Connection error: {err_msg[:120]}",
                "model": self.model,
            }

    def generate(
        self,
        prompt: str,
        system_prompt: Optional[str] = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> str:
        """Execute chat completion request."""
        if not self.api_key and "localhost" not in self.base_url and "127.0.0.1" not in self.base_url:
            raise ValueError(f"{self.provider_name} API Key is not configured.")

        endpoint = self._get_chat_endpoint()
        headers = self._get_headers()
        sys_msg = system_prompt or ANALYST_SYSTEM_PROMPT

        messages = [
            {"role": "system", "content": sys_msg},
            {"role": "user", "content": prompt},
        ]

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature if temperature is not None else self.temperature,
            "max_tokens": max_tokens if max_tokens is not None else self.max_tokens,
        }

        cli = self.client or httpx.Client(timeout=self.timeout, follow_redirects=True)
        close_cli = self.client is None
        try:
            resp = cli.post(endpoint, json=payload, headers=headers)
            if resp.status_code == 404 and endpoint.endswith("/v1/chat/completions"):
                root_endpoint = endpoint[:-21] + "/chat/completions"
                try:
                    root_resp = cli.post(root_endpoint, json=payload, headers=headers)
                    if root_resp.status_code in (200, 400, 401, 429):
                        resp = root_resp
                except Exception:
                    pass
        finally:
            if close_cli:
                cli.close()
        if resp.status_code == 200:
            try:
                data = resp.json()
            except Exception as e:
                raise ValueError(f"Malformed JSON in response from {self.provider_name}: {e}")

            choices = data.get("choices", [])
            if choices and isinstance(choices, list) and "message" in choices[0]:
                msg = choices[0]["message"]
                content = msg.get("content")
                if content is None:
                    content = msg.get("reasoning_content") or ""
                raw_text = str(content).strip()
                # Sanitize <think>...</think> and <thinking>...</thinking> tags emitted by reasoning models
                cleaned = re.sub(r"<(?:think|thinking)>.*?</(?:think|thinking)>", "", raw_text, flags=re.DOTALL).strip()
                if cleaned.startswith("Here's a thinking process:") and "\n\n" in cleaned:
                    parts = cleaned.split("\n\n", 1)
                    if any(sec in parts[1] for sec in ["OBSERVED", "COMPUTED", "INTERPRETED", "NOT ESTABLISHED"]):
                        cleaned = parts[1].strip()
                return cleaned if cleaned else raw_text
            raise ValueError(f"Malformed response format from {self.provider_name}")
        elif resp.status_code == 401:
            raise PermissionError(f"{self.provider_name}: HTTP 401 Unauthorized.")
        elif resp.status_code == 429:
            raise RuntimeError(f"{self.provider_name}: HTTP 429 Rate limit or quota exceeded.")
        else:
            raise RuntimeError(f"{self.provider_name}: HTTP {resp.status_code} - {resp.text[:200]}")

    def analyze(
        self,
        query_or_context: Any,
        context_or_prompt: Optional[Any] = None,
    ) -> str:
        """Synthesize analytical response from context or formatted prompt."""
        if isinstance(context_or_prompt, str) and context_or_prompt.strip():
            # Formatted prompt passed directly (e.g. analyze(context, formatted_prompt) or analyze(query, prompt))
            prompt = context_or_prompt
        elif isinstance(query_or_context, dict) and "formatted_prompt" in query_or_context and query_or_context["formatted_prompt"]:
            # Structured context dict containing formatted_prompt key
            prompt = query_or_context["formatted_prompt"]
        elif isinstance(query_or_context, dict):
            # Basic prompt serialization fallback when no formatted prompt was supplied
            prompt = f"RESEARCH INQUIRY:\n{query_or_context.get('query', '')}\n\nCONTEXT:\n{query_or_context}"
        else:
            prompt = str(query_or_context)

        return self.generate(prompt, ANALYST_SYSTEM_PROMPT)

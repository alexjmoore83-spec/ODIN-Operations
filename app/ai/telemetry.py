"""
Authoritative AI Telemetry Module.
Central source of truth for runtime execution telemetry across AI Providers, Gateway, and Routers.

Provides standardized resolution for:
1. SERVICE / PROVIDER (e.g. OpenRouter, NVIDIA, Google Gemini, Ollama Cloud, Mock, Local Ollama, LM Studio)
2. MODEL (Exact invoked model identifier)
3. ROUTE (Direct, Specific, Automatic, Fallback, Offline/Mock)
4. RUNTIME (Cloud/API, M4 / Metal, Mock/offline)
5. REQUEST STATUS (success, timeout, rate_limit, server_error, failed)
6. LATENCY (Actual execution duration in milliseconds)
7. FALLBACK HISTORY (Chronological sequence of attempted failovers)
"""

from typing import Dict, Any, Optional, List


def resolve_service_name(provider_name: Optional[str] = None, provider_key: Optional[str] = None) -> str:
    """
    Return clean, authoritative service/provider name.
    Strictly prevents composite fallback chains (e.g. 'Google Gemini → OpenRouter')
    from leaking into the primary service identity.
    """
    key = (provider_key or "").lower().strip()
    name = (provider_name or "").strip()

    if key == "mock" or "mock" in name.lower():
        return "Mock"
    if key == "openrouter" or "openrouter" in name.lower():
        return "OpenRouter"
    if key == "nvidia" or "nvidia" in name.lower():
        return "NVIDIA"
    if key == "gemini" or "gemini" in name.lower():
        return "Google Gemini"
    if key == "ollama_cloud" or "ollama cloud" in name.lower():
        return "Ollama Cloud"
    if "lm studio" in name.lower() or "1234" in name.lower():
        return "LM Studio"
    if "local ollama" in name.lower() or (key == "openai_compatible" and "ollama" in name.lower()):
        return "Local Ollama"
    if key == "openai_compatible" or "generic" in name.lower():
        return "Generic OpenAI-Compatible"
    return name or key.title() or "Unknown"


def resolve_runtime(
    provider: Any = None,
    provider_key: Optional[str] = None,
    base_url: Optional[str] = None,
    provider_name: Optional[str] = None,
) -> str:
    """
    Determine the actual execution environment where inference occurred.
    - 'Mock/offline': MockProvider execution
    - 'M4 / Metal': Local host inference on Apple Silicon (e.g. Local Ollama, LM Studio)
    - 'Cloud/API': Remote cloud REST API inference (Gemini, OpenRouter, NVIDIA, Ollama Cloud)
    """
    if provider is not None and hasattr(provider, "runtime"):
        return provider.runtime

    key = (provider_key or "").lower().strip()
    name = (provider_name or "").lower().strip()
    if key == "mock" or "mock" in name:
        return "Mock/offline"

    url = (base_url or "").lower().strip()
    # Check for local loopback addresses indicating on-device inference
    if any(loc in url for loc in ["localhost", "127.0.0.1", "0.0.0.0", "::1", ".local"]):
        return "M4 / Metal"

    return "Cloud/API"


def create_authoritative_telemetry(
    provider_name: str,
    provider_key: str,
    model: str,
    routing_mode: str,
    runtime: str,
    status: str,
    latency_ms: float,
    fallback_used: bool = False,
    fallback_history: Optional[List[Dict[str, Any]]] = None,
    error: Optional[str] = None,
    failure_category: Optional[str] = None,
    health_state: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Construct standardized, authoritative telemetry dictionary reflecting
    actual execution result.
    """
    service = resolve_service_name(provider_name, provider_key)
    fallback_history = fallback_history or []

    # Format route based on actual router decision
    if provider_key == "mock":
        route = "Fallback (Offline Mock)" if fallback_used else "Offline/Mock"
        route_badge = route
    elif routing_mode == "specific":
        route = "Specific"
        route_badge = "Specific"
    elif routing_mode == "automatic":
        if fallback_used and fallback_history:
            failed_services = [resolve_service_name(f.get("provider"), f.get("provider_key")) for f in fallback_history]
            fallback_seq = " → ".join(failed_services + [service])
            route = "Fallback"
            route_badge = f"Fallback ({fallback_seq})"
        else:
            route = "Automatic"
            route_badge = "Automatic"
    else:  # fallback routing mode
        if fallback_used and fallback_history:
            failed_services = [resolve_service_name(f.get("provider"), f.get("provider_key")) for f in fallback_history]
            fallback_seq = " → ".join(failed_services + [service])
            route = "Fallback"
            route_badge = f"Fallback ({fallback_seq})"
        else:
            # Primary candidate in chain succeeded directly without failover
            route = "Direct"
            route_badge = "Direct"

    fallback_sequence = None
    if fallback_history:
        failed_services = [resolve_service_name(f.get("provider"), f.get("provider_key")) for f in fallback_history]
        fallback_sequence = " → ".join(failed_services + [service])

    # Canonical model naming for Mock
    model_canonical = "MockProvider" if service == "Mock" and model in ["offline-deterministic-mock", "offline-mock"] else model

    return {
        "service": service,
        "provider": service,
        "provider_name": service,
        "provider_chain": fallback_sequence or service,
        "selected_provider": provider_key,
        "model": model_canonical,
        "model_used": model,
        "selected_model": model,
        "route": route,
        "route_badge": route_badge,
        "routing_mode": routing_mode,
        "runtime": runtime,
        "status": status,
        "request_status": status,
        "provider_status": status,
        "latency_ms": latency_ms,
        "fallback_used": fallback_used or len(fallback_history) > 0,
        "fallback_attempted": fallback_used or len(fallback_history) > 0,
        "fallback_count": len(fallback_history),
        "fallback_history": fallback_history,
        "fallback_sequence": fallback_sequence,
        "health_state": health_state or {},
        "failure_category": failure_category,
        "error": error,
    }


def format_authoritative_telemetry(result: Dict[str, Any]) -> Dict[str, Any]:
    """
    Extract or convert an agent execution result dictionary into a standardized
    authoritative telemetry record.
    """
    r_tel = result.get("routing_telemetry", {})
    if r_tel and "service" in r_tel and "runtime" in r_tel:
        return dict(r_tel)

    provider_name = result.get("service") or result.get("provider_name") or r_tel.get("service") or r_tel.get("selected_provider", "Mock")
    provider_key = result.get("provider_key") or r_tel.get("selected_provider", "mock")
    model = result.get("model") or result.get("model_used") or r_tel.get("model") or r_tel.get("selected_model", "default")
    routing_mode = r_tel.get("routing_mode", "fallback")
    runtime = result.get("runtime") or r_tel.get("runtime") or resolve_runtime(provider_key=provider_key, provider_name=provider_name)
    status = "success" if result.get("success", True) else (r_tel.get("failure_category") or "failed")
    latency_ms = float(result.get("latency_ms", r_tel.get("latency_ms", 0.0)))
    fallback_used = result.get("fallback_used", False)
    fallback_history = result.get("fallback_history", [])
    error = result.get("error")
    failure_cat = r_tel.get("failure_category")
    health = r_tel.get("health_state", {})

    return create_authoritative_telemetry(
        provider_name=provider_name,
        provider_key=provider_key,
        model=model,
        routing_mode=routing_mode,
        runtime=runtime,
        status=status,
        latency_ms=latency_ms,
        fallback_used=fallback_used,
        fallback_history=fallback_history,
        error=error,
        failure_category=failure_cat,
        health_state=health,
    )
